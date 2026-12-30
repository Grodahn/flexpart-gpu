! Direct driver of the unmodified FLEXPART 11.2 `advance` with a density that depends on place, time
! and height (#625 D).
!
! Density and gradient are the stored original fields of density-gradient-625-v1. A local step of fixed
! length needs ctl = 0 and mintime = step (#630). The passes of the PBL loop become visible by repeating
! `advance` from the same start with LSYNCTIME = the end of each pass. Mean wind and settling are zero.
!
! The pair is local to adv_in_pbl. After each pass the driver calls the same routines with the same
! arguments at the start height of that pass. It contains no interpolation and no turbulence formula.
!
!   density_drift_oracle <input> <output>
program density_drift_oracle
  use par_mod, only: dp, maxrand
  use com_mod
  use point_mod, only: grid_dx => dx, grid_dy => dy, grid_xlon0 => xlon0, grid_ylat0 => ylat0
  use windfields_mod
  use interpol_mod, only: alloc_interpol, init_interpol, interpol_pbl, interpol_pbl_short
  use random_mod, only: alloc_random, dealloc_random, ran3, iseed1
  use particle_mod, only: part
  use advance_mod, only: advance
  use turbulence_mod, only: ust, wst, ol, h, sigw, dsigwdz, tlw
  implicit none
  integer :: unit_in, unit_out, interval, groups, lanes, max_passes, g, lane, pass, i, j, m, cursor, itime
  character(len=512) :: argument
  character(len=16), allocatable :: name(:)
  integer, allocatable :: step(:), passes(:), direction(:), with_gradient(:), lane_time(:), lane_sign(:)
  real, allocatable :: state(:,:), start(:,:), eta(:,:,:), gradient(:,:,:,:)
  real :: z_before, w_before, rhoa, rhograd
  integer :: sign_before

  call get_command_argument(1, argument); open(newunit=unit_in, file=trim(argument), status='old', action='read')
  call get_command_argument(2, argument); open(newunit=unit_out, file=trim(argument), status='new', action='write')
  read(unit_in,*) nx, ny, nz, interval
  call prepare_grid
  read(unit_in,*) height(1:nz)
  do m=1,2
    do j=0,ny-1
      do i=0,nx-1
        read(unit_in,*) rho(i,j,1:nz,m)
        read(unit_in,*) drhodz(i,j,1:nz,m)
      end do
    end do
  end do
  allocate(gradient, source=drhodz)
  read(unit_in,*) groups, lanes, max_passes
  allocate(name(groups), step(groups), passes(groups), direction(groups), with_gradient(groups))
  allocate(state(4,lanes), lane_time(lanes), start(4,lanes), lane_sign(lanes), eta(ifine,max_passes,lanes))
  do g=1,groups
    read(unit_in,*) name(g), step(g), passes(g), direction(g), with_gradient(g)
  end do
  do lane=1,lanes
    read(unit_in,*) state(:,lane), lane_time(lane), start(:,lane), lane_sign(lane)
    do pass=1,max_passes
      read(unit_in,*) eta(:,pass,lane)
    end do
  end do
  close(unit_in)

  ! advance_mod.f90:160 with the ran3 state of a new model start, which every call below has.
  call restart_random
  cursor=int(ran3(iseed1(0),0)*real(maxrand-1))+1
  if (cursor+max_passes*(3+ifine)>maxrand) error stop 'the table index wraps'

  do g=1,groups
    drhodz=gradient
    if (with_gradient(g)==0) drhodz=0.
    ldirect=direction(g); mintime=step(g)
    if (ldirect==1) then
      memind(1)=1; memind(2)=2; memtime(1)=0; memtime(2)=interval
    else
      memind(1)=2; memind(2)=1; memtime(1)=interval; memtime(2)=0
    end if
    do lane=1,lanes
      call run_lane
    end do
  end do
  close(unit_out)

contains

  subroutine prepare_grid
    nxmax=nx; nymax=ny; nxfield=nx; nxmin1=nx-1; nymin1=ny-1
    nuvzmax=nz; nwzmax=nz; nzmax=nz; nuvz=nz; nwz=nz; nmixz=nz
    numbnests=0; xglobal=.false.; sglobal=.false.; nglobal=.false.
    lcw=.false.; lcwsum=.false.; ipin=0; loutrestart=-1; iout=1
    grid_dx=1.; grid_dy=1.; grid_xlon0=0.; grid_ylat0=0.; dxconst=1./111200.; dyconst=1./111200.
    DRYDEP=.false.; mdomainfill=0; numthreads=1; nspec=1; maxspec=1
    ! readoptions_mod.f90:645-653,786-794 for IFINE 4, CBLFLAG 0, LTURBULENCE 1.
    turbswitch=.true.; cblflag=0; method=1; ifine=4; fine=1./real(ifine); ctl=0.
    lturbulence=1; lmesoscale_turb=.false.; lsettling=.false.
    if (log_interpol) error stop 'unexpected original configuration'
    call alloc_fixedfields
    call alloc_windfields
    call alloc_com
    call alloc_interpol
    call alloc_random(1)
    uu=0.; vv=0.; ww=0.; tt=280.; tropopause=12000.
    allocate(part(1))
  end subroutine prepare_grid

  subroutine restart_random
    call dealloc_random
    call alloc_random(1)
  end subroutine restart_random

  subroutine run_lane
    ustar=state(1,lane); wstar=state(2,lane); oli=state(3,lane); hmix=state(4,lane)
    itime=lane_time(lane)
    ! turbulence_mod.f90:75,136,143,184: two horizontal numbers, then the numbers cursor+2+i.
    rannumb=0.
    do pass=1,passes(g)
      rannumb(cursor+(pass-1)*(3+ifine)+3:cursor+(pass-1)*(3+ifine)+2+ifine)=eta(:,pass,lane)
    end do
    z_before=start(3,lane); w_before=start(4,lane); sign_before=lane_sign(lane)
    do pass=1,passes(g)
      call release
      call restart_random
      lsynctime=direction(g)*pass*step(g)
      call advance(itime, 1, 0)
      if (part(1)%nstop) error stop 'the original stopped the particle'
      if (part(1)%turbvel%u/=0. .or. part(1)%turbvel%v/=0.) error stop 'horizontal turbulence'
      call write_row
      z_before=real(part(1)%z); w_before=part(1)%turbvel%w; sign_before=part(1)%icbt
    end do
  end subroutine run_lane

  subroutine release
    part(1)%xlon=real(start(1,lane),dp); part(1)%ylat=real(start(2,lane),dp); part(1)%z=real(start(3,lane),dp)
    part(1)%turbvel%u=0.; part(1)%turbvel%v=0.; part(1)%turbvel%w=start(4,lane)
    part(1)%mesovel%u=0.; part(1)%mesovel%v=0.; part(1)%mesovel%w=0.
    part(1)%icbt=int(lane_sign(lane),2); part(1)%settling=0.; part(1)%idt=step(g)
    part(1)%nstop=.false.; part(1)%alive=.true.; part(1)%tstart=0
    part(1)%npoint=1; part(1)%nclass=1
  end subroutine release

  subroutine write_row
    real :: end_state(3)
    end_state=[sigw, dsigwdz, tlw]
    call init_interpol(itime, start(1,lane), start(2,lane), z_before, 0.)
    call interpol_pbl(itime, start(1,lane), start(2,lane), z_before, 0., 1)
    call interpol_pbl_short(z_before, rhoa, rhograd, 1)
    write(unit_out,'(a,4(1x,i0),1x,z16.16,12(1x,z8.8))') trim(name(g)), lane, pass, sign_before, part(1)%icbt, &
      transfer(part(1)%z, 0_8), bits(z_before), bits(w_before), bits(rhoa), bits(rhograd), bits(ust), bits(wst), &
      bits(ol), bits(h), bits(part(1)%turbvel%w), bits(end_state(1)), bits(end_state(2)), bits(end_state(3))
  end subroutine write_row

  integer function bits(value)
    real, intent(in) :: value
    bits=transfer(value, 0)
  end function bits
end program density_drift_oracle
