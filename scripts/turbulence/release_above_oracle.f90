! Direct driver of a particle that the unmodified FLEXPART 11.2 releases above the boundary layer, and of
! its first steps above and in the layer (#650).
!
! Each lane calls initialise_mod::init_particle with prescribed numbers and then advance_mod::advance once
! for each synchronization interval. Rows: I after the release, A after each interval.
! Grid, fields and the prescription of the numbers are those of above_pbl_oracle.f90 (#643).
!
! The driver contains no turbulence, release, boundary or transport formula.
!
!   release_above_oracle <input> <output>
program release_above_oracle
  use par_mod, only: dp, maxrand
  use com_mod
  use point_mod, only: grid_dx => dx, grid_dy => dy, grid_xlon0 => xlon0, grid_ylat0 => ylat0
  use windfields_mod
  use interpol_mod, only: alloc_interpol
  use random_mod
  use particle_mod, only: part
  use initialise_mod, only: init_particle
  use advance_mod, only: advance
  use turbulence_mod, only: hanna, sigw, h, zeta, ust, wst, ol
  implicit none
  integer, parameter :: memory_interval=8192   ! a power of two keeps constant fields exact in time interpolation
  integer, parameter :: release_numbers=3
  integer :: unit_in, unit_out, tape_length, cases, c
  character(len=512) :: argument
  type :: random_state
    integer :: seed, iff, inext, inextp, table(55)
  end type random_state

  call get_command_argument(1, argument); open(newunit=unit_in, file=trim(argument), status='old', action='read')
  call get_command_argument(2, argument); open(newunit=unit_out, file=trim(argument), status='new', action='write')
  rannumb=0.
  call prepare_grid
  read(unit_in,*) cases, tape_length
  do c=1,cases
    call run_case
  end do
  close(unit_out)

contains

  ! Constant prescribed fields on the grid of the #630 and #643 drivers.
  subroutine prepare_grid
    nxmax=3; nymax=3; nx=3; ny=3; nxfield=3; nxmin1=2; nymin1=2
    nuvzmax=3; nwzmax=3; nzmax=3; nuvz=3; nwz=3; nz=3; nmixz=3
    numbnests=0; xglobal=.false.; sglobal=.false.; nglobal=.false.
    lcw=.false.; lcwsum=.false.; ipin=0; loutrestart=-1; iout=1
    grid_dx=1.; grid_dy=1.; grid_xlon0=0.; grid_ylat0=0.; dxconst=1./111200.; dyconst=1./111200.
    DRYDEP=.false.; mdomainfill=0; numthreads=1; nspec=1; maxspec=1
    ! readoptions_mod.f90:645-653,786-794 for CTL >= 0.1, IFINE 4, CBLFLAG 0, LTURBULENCE 1.
    turbswitch=.true.; cblflag=0; method=1; ifine=4; fine=1./real(ifine)
    lturbulence=1; lmesoscale_turb=.false.; lsettling=.false.
    if (log_interpol) error stop 'unexpected original configuration'
    call alloc_fixedfields
    call alloc_windfields
    call alloc_com
    call alloc_interpol
    call alloc_random(1)
    height(1:3)=[0., 1024., 16384.]
    uu=0.; vv=0.; ww=0.; rho=1.; drhodz=0.; tt=280.
    allocate(part(1))
    memind(3)=1
  end subroutine prepare_grid

  subroutine run_case
    integer :: direction, interval, calls, heights, lanes, k, lane, call_index, lane_height
    real :: tropop, case_u, case_v, p_ust, p_wst, p_oli, z0, drawn(release_numbers)
    real, allocatable :: h_call(:), w_call(:), tape(:,:,:)
    character(len=40) :: name
    read(unit_in,*) name, direction, interval, calls, heights, lanes, tropop, case_u, case_v, p_ust, p_wst, p_oli
    allocate(h_call(calls), w_call(calls), tape(tape_length,calls,heights))
    do k=1,calls
      read(unit_in,*) h_call(k), w_call(k)
    end do
    do lane_height=1,heights
      do k=1,calls
        read(unit_in,*) tape(:,k,lane_height)
      end do
    end do
    ldirect=direction; memtime(1)=0; memtime(2)=memory_interval*direction; memind(1)=1; memind(2)=2
    lsynctime=interval*direction; ctl=0.; mintime=interval
    tropopause=tropop; uu=case_u; vv=case_v; ustar=p_ust; wstar=p_wst; oli=p_oli
    do lane=1,lanes
      read(unit_in,*) lane_height, z0, drawn
      hmix=h_call(1); ww=w_call(1)
      call release(z0, drawn)
      call write_state('I', trim(name), lane, 0)
      do call_index=1,calls
        hmix=h_call(call_index); ww=w_call(call_index)
        call fill_numbers(tape(:,call_index,lane_height))
        call advance((call_index-1)*interval*direction, 1, 0)
        if (part(1)%nstop) error stop 'the original stopped a particle'
        call write_state('A', trim(name), lane, call_index)
      end do
    end do
    deallocate(h_call, w_call, tape)
  end subroutine run_case

  ! Values that init_particle must set are set wrongly here.
  subroutine release(z, numbers)
    real, intent(in) :: z, numbers(release_numbers)
    part(1)%xlon=1._dp; part(1)%ylat=1._dp; part(1)%z=real(z,dp)
    part(1)%turbvel%u=-99.; part(1)%turbvel%v=-99.; part(1)%turbvel%w=-99.
    part(1)%mesovel%u=0.; part(1)%mesovel%v=0.; part(1)%mesovel%w=0.
    part(1)%icbt=-1_2; part(1)%idt=-99; part(1)%settling=0.
    part(1)%nstop=.false.; part(1)%alive=.true.; part(1)%tstart=0
    part(1)%npoint=1; part(1)%nclass=1
    sigw=-99.; h=-99.
    call fill_numbers(numbers)
    call init_particle(0, 1, 0)
  end subroutine release

  subroutine write_state(kind, label, lane, call_index)
    character(len=*), intent(in) :: kind, label
    integer, intent(in) :: lane, call_index
    real :: next_sigw
    ! After a release: the value that init_particle left. Later: the scale of a step in the layer that
    ! starts here, as in the #643 driver.
    next_sigw=sigw
    if (kind=='A') then
      zeta=real(part(1)%z)/h
      next_sigw=0.
      if (zeta<=1.) then
        ! A step above the layer leaves the layer values of an earlier step (addendum 1).
        ust=ustar(1,1,1,1); wst=wstar(1,1,1,1); ol=1./oli(1,1,1,1)
        call hanna(real(part(1)%z))
        next_sigw=sigw
      end if
    end if
    write(unit_out,'(2(a,1x),2(i0,1x),3(es23.16,1x),5(es16.9,1x),i0,1x,i0)') kind, label, lane, call_index, &
      part(1)%z, part(1)%xlon, part(1)%ylat, part(1)%turbvel%u, part(1)%turbvel%v, part(1)%turbvel%w, &
      next_sigw, h, part(1)%icbt, part(1)%idt
  end subroutine write_state

  ! The next call of advance or init_particle draws its table index with this expression
  ! (advance_mod.f90:160, initialise_mod.f90:707). The prescribed numbers are repeated from there on. An index too near the end of the table is drawn
  ! again, because the original restarts at entry 1 there. The index selects no number of its own.
  subroutine fill_numbers(numbers)
    real, intent(in) :: numbers(:)
    type(random_state) :: state
    integer, parameter :: window=1000   ! one release or one step
    integer :: cursor, i
    do
      call save_random(state)
      cursor=int(ran3(iseed1(0),0)*real(maxrand-1))+1
      if (cursor+window<=maxrand) exit
    end do
    call restore_random(state)
    do i=0,window-1
      rannumb(cursor+i)=numbers(mod(i,size(numbers))+1)
    end do
  end subroutine fill_numbers

  subroutine save_random(state)
    type(random_state), intent(out) :: state
    state%seed=iseed1(0); state%iff=ran3_iff(0); state%inext=ran3_inext(0); state%inextp=ran3_inextp(0)
    state%table=ma(:,0)
  end subroutine save_random

  subroutine restore_random(state)
    type(random_state), intent(in) :: state
    iseed1(0)=state%seed; ran3_iff(0)=state%iff; ran3_inext(0)=state%inext; ran3_inextp(0)=state%inextp
    ma(:,0)=state%table
  end subroutine restore_random

end program release_above_oracle
