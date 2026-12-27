! Direct driver of the unmodified FLEXPART 11.2 particle initialization in the PBL (#635).
!
! It calls init_particle on a constant synthetic grid and records the state before the first
! advance. It contains no turbulence or initialization formula. The product w = w/sigw * sigw is
! the only derived value; the original forms it in its first step proposal.
!
! init_particle does not return its table index. A call with rannumb(i) = i from the same ran3
! state shows it, because w/sigw is the unscaled table entry. The ran3 state is then restored and
! the recorded call uses the real table.
!
!   release_state_oracle <input> <output>
program release_state_oracle
  use par_mod, only: dp, maxrand
  use com_mod
  use point_mod, only: grid_dx => dx, grid_dy => dy, grid_xlon0 => xlon0, grid_ylat0 => ylat0
  use windfields_mod
  use interpol_mod, only: alloc_interpol
  use random_mod, only: alloc_random, dealloc_random, gasdev1, iseed1, ran3_iff, ran3_inext, ran3_inextp, ma
  use particle_mod, only: part
  use initialise_mod, only: init_particle
  use advance_mod, only: advance
  use turbulence_mod, only: windalign, ust, wst, ol, h, sigu, sigv, sigw, dsigwdz, tlu, tlv, tlw
  implicit none
  integer, parameter :: interval=8192   ! a power of two keeps constant fields exact in time interpolation
  integer :: unit_in, unit_out, profiles, lanes, period, schedules, i, s
  real :: wind_u, wind_v
  real, allocatable :: p_ust(:), p_wst(:), p_ol(:), p_h(:), lane_z(:), table(:), default_table(:)
  integer, allocatable :: lane_id(:), lane_profile(:), lane_time(:), step(:), substeps(:)
  character(len=32), allocatable :: schedule(:)
  character(len=512) :: path_in, path_out

  call get_command_argument(1, path_in); open(newunit=unit_in, file=trim(path_in), status='old', action='read')
  call get_command_argument(2, path_out); open(newunit=unit_out, file=trim(path_out), status='new', action='write')
  read(unit_in,*) profiles, lanes, period, schedules
  read(unit_in,*) wind_u, wind_v
  allocate(p_ust(profiles), p_wst(profiles), p_ol(profiles), p_h(profiles))
  allocate(lane_id(lanes), lane_profile(lanes), lane_time(lanes), lane_z(lanes), table(period))
  allocate(schedule(schedules), step(schedules), substeps(schedules), default_table(maxrand+2))
  do i=1,profiles
    read(unit_in,*) p_ust(i), p_wst(i), p_ol(i), p_h(i)
  end do
  do i=1,lanes
    read(unit_in,*) lane_id(i), lane_profile(i), lane_time(i), lane_z(i)
  end do
  do i=1,schedules
    read(unit_in,*) schedule(i), step(i), substeps(i)
  end do
  read(unit_in,*) table
  close(unit_in)

  call prepare_grid
  call make_default_table
  do s=1,schedules
    call run('prescribed', s)
    call run('default', s)
  end do
  close(unit_out)

contains

  subroutine prepare_grid
    nxmax=3; nymax=3; nx=3; ny=3; nxfield=3; nxmin1=2; nymin1=2
    nuvzmax=3; nwzmax=3; nzmax=3; nuvz=3; nwz=3; nz=3; nmixz=3
    numbnests=0; xglobal=.false.; sglobal=.false.; nglobal=.false.
    lcw=.false.; lcwsum=.false.; ipin=0; loutrestart=-1; iout=1
    grid_dx=1.; grid_dy=1.; grid_xlon0=0.; grid_ylat0=0.; dxconst=1./111200.; dyconst=1./111200.
    memind(1)=1; memind(2)=2; memind(3)=1; memtime(1)=0; memtime(2)=interval
    DRYDEP=.false.; mdomainfill=0; numthreads=1; nspec=1; maxspec=1; ldirect=1
    ! readoptions_mod.f90:624-653,786-794 for CTL 5, CBLFLAG 0, LTURBULENCE 1.
    turbswitch=.true.; cblflag=0; ctl=1./5.; method=1; mintime=1
    lturbulence=1; lmesoscale_turb=.false.; lsettling=.false.
    if (log_interpol) error stop 'unexpected original configuration'
    call alloc_fixedfields
    call alloc_windfields
    call alloc_com
    call alloc_interpol
    call alloc_random(1)
    height(1:3)=[0., 1024., 16384.]
    uu=wind_u; vv=wind_v; ww=0.; rho=1.; drhodz=0.; tt=280.; tropopause=12000.
    allocate(part(lanes))
  end subroutine prepare_grid

  ! FLEXPART.f90:191,227-234.
  subroutine make_default_table
    integer :: j, idummy
    idummy=-320
    rannumb=0.
    do j=1,maxrand-1,2
      call gasdev1(idummy,rannumb(j),rannumb(j+1))
    end do
    call gasdev1(idummy,rannumb(maxrand),rannumb(maxrand-1))
    default_table=rannumb
  end subroutine make_default_table

  subroutine load_table(name)
    character(len=*), intent(in) :: name
    integer :: j
    if (name=='prescribed') then
      do j=1,size(rannumb)
        rannumb(j)=table(mod(j-1,period)+1)
      end do
    else if (name=='default') then
      rannumb=default_table
    else
      do j=1,size(rannumb)
        rannumb(j)=real(j)
      end do
    end if
  end subroutine load_table

  subroutine run(name, s)
    character(len=*), intent(in) :: name
    integer, intent(in) :: s
    integer :: lane, p, index, seed, iff, inext, inextp, state(55)
    real :: u_x, v_y
    ! The ran3 state of a new model start.
    call dealloc_random
    call alloc_random(1)
    lsynctime=step(s); ifine=substeps(s); fine=1./real(ifine)
    write(unit_out,'(4(a,1x),2(l1,1x),6(i0,1x),es16.9)') 'C', name, trim(schedule(s)), 'configuration', &
      turbswitch, lmesoscale_turb, cblflag, method, mintime, lsynctime, ifine, maxrand, ctl
    do lane=1,lanes
      p=lane_profile(lane)
      hmix=p_h(p); ustar=p_ust(p); wstar=p_wst(p); oli=1./p_ol(p)
      seed=iseed1(0); iff=ran3_iff(0); inext=ran3_inext(0); inextp=ran3_inextp(0); state=ma(:,0)
      call load_table('index')
      call release(lane)
      index=nint(part(lane)%turbvel%w)-2
      iseed1(0)=seed; ran3_iff(0)=iff; ran3_inext(0)=inext; ran3_inextp(0)=inextp; ma(:,0)=state
      call load_table(name)
      call release(lane)
      write(unit_out,'(3(a,1x),4(i0,1x),12(es16.9,1x))') 'P', name, trim(schedule(s)), &
        lane_id(lane), p, lane_time(lane), index, real(part(lane)%z), ust, wst, ol, h, &
        sigu, sigv, sigw, dsigwdz, tlu, tlv, tlw
      ! Along-wind and cross-wind components in the x and y directions of the grid.
      call windalign(wind_u, wind_v, part(lane)%turbvel%u, part(lane)%turbvel%v, u_x, v_y)
      write(unit_out,'(3(a,1x),i0,9(1x,es16.9),2(1x,i0))') 'I', name, trim(schedule(s)), lane_id(lane), &
        rannumb(index:index+2), part(lane)%turbvel%u, part(lane)%turbvel%v, part(lane)%turbvel%w, &
        part(lane)%turbvel%w*sigw, u_x, v_y, part(lane)%icbt, part(lane)%idt
      ! The next initialization follows the first interval of this particle.
      call advance(lane_time(lane), lane, 0)
      write(unit_out,'(3(a,1x),i0,4(1x,es16.9),1x,i0)') 'A', name, trim(schedule(s)), lane_id(lane), &
        real(part(lane)%z), part(lane)%turbvel%u, part(lane)%turbvel%v, part(lane)%turbvel%w, part(lane)%icbt
    end do
  end subroutine run

  ! A released particle on a grid point. Values that init_particle must set are set wrongly here.
  subroutine release(lane)
    integer, intent(in) :: lane
    part(lane)%xlon=1._dp; part(lane)%ylat=1._dp; part(lane)%z=real(lane_z(lane),dp)
    part(lane)%turbvel%u=-99.; part(lane)%turbvel%v=-99.; part(lane)%turbvel%w=-99.
    part(lane)%mesovel%u=0.; part(lane)%mesovel%v=0.; part(lane)%mesovel%w=0.
    part(lane)%icbt=-1_2; part(lane)%idt=-99; part(lane)%settling=0.
    part(lane)%nstop=.false.; part(lane)%alive=.true.; part(lane)%tstart=lane_time(lane)
    part(lane)%npoint=1; part(lane)%nclass=1
    call init_particle(lane_time(lane), lane, 0)
  end subroutine release
end program release_state_oracle
