! Direct driver of the unmodified FLEXPART 11.2 direction of the horizontal turbulence (#757).
!
! It calls `advance_mod::advance` with prescribed fields, forward and backward. CTL = 0, so `mintime`
! gives the length of each pass and decides whether `petterssen_corr` runs (advance_mod.f90:299):
!
!   row 1   mintime = |LSYNCTIME| + 1: the call ends after the first `update_xy`
!   row 2   mintime = |LSYNCTIME|:     the complete call
!   row V   several passes: repeated from the same start with LSYNCTIME = the end of each pass, for the
!           wind and the velocity of this pass. The last call is the complete one (row 2).
!
! u and v are the module variables of `interpol_mod`: the wind of the last pass in rows 1 and V, half of
! the wind difference in row 2 after a correction. The driver contains no transport formula.
!
!   wind_frame_oracle <input> <output>
program wind_frame_oracle
  use par_mod, only: dp, pi, r_earth
  use com_mod
  use point_mod, only: grid_dx => dx, grid_dy => dy, grid_xlon0 => xlon0, grid_ylat0 => ylat0
  use windfields_mod
  use interpol_mod, only: alloc_interpol, wind_u => u, wind_v => v
  use random_mod
  use particle_mod, only: part
  use advance_mod, only: advance
  implicit none
  integer :: unit_in, unit_out, rows, row, interval, memory_interval, local_step, k
  character(len=512) :: argument
  real :: position(3), velocity(3), u1(3), u2(3), v1(3), v2(3), h_now, ust_now, wst_now, oli_now

  call get_command_argument(1, argument); open(newunit=unit_in, file=trim(argument), status='old', action='read')
  call get_command_argument(2, argument); open(newunit=unit_out, file=trim(argument), status='new', action='write')
  read(unit_in,*) nx, ny, grid_dx, grid_dy, grid_xlon0, grid_ylat0
  call prepare_grid
  read(unit_in,*) height(1:3), h_now, ust_now, wst_now, oli_now
  hmix=h_now; ustar=ust_now; wstar=wst_now; oli=oli_now
  read(unit_in,*) interval, memory_interval
  write(unit_out,'(a,2(1x,es16.9))') 'G', dxconst, dyconst
  read(unit_in,*) rows
  do row=1,rows
    read(unit_in,*) ldirect, local_step, position, velocity, u1, v1, u2, v2
    memtime(1)=0; memtime(2)=memory_interval*ldirect
    do k=1,3
      uu(:,:,k,1)=u1(k); uu(:,:,k,2)=u2(k)
      vv(:,:,k,1)=v1(k); vv(:,:,k,2)=v2(k)
    end do
    if (local_step==interval) then
      call run(interval, interval, interval+1); call write_row('1', 1)
      call run(interval, interval, interval);   call write_row('2', 1)
    else
      do k=1,interval/local_step
        ! The first pass alone would fill LSYNCTIME and start the correction, which overwrites u and v.
        call run(k*local_step, local_step, merge(local_step+1, local_step, k==1)); call write_row('V', k)
      end do
      call write_row('2', interval/local_step)
    end if
  end do
  close(unit_out)

contains

  ! Constant prescribed fields on the regional grid, as in the #743 driver.
  subroutine prepare_grid
    nxmax=nx; nymax=ny; nxfield=nx; nxmin1=nx-1; nymin1=ny-1
    nuvzmax=3; nwzmax=3; nzmax=3; nuvz=3; nwz=3; nz=3; nmixz=3
    numbnests=0; xglobal=.false.; sglobal=.false.; nglobal=.false.
    lcw=.false.; lcwsum=.false.; ipin=0; loutrestart=-1; iout=1
    dxconst=180./(grid_dx*r_earth*pi); dyconst=180./(grid_dy*r_earth*pi)   ! windfields_mod.f90:546-547
    DRYDEP=.false.; mdomainfill=0; numthreads=1; nspec=1; maxspec=1
    ! readoptions_mod.f90:645-653,786-794 for IFINE 4, CBLFLAG 0, LTURBULENCE 1.
    turbswitch=.true.; cblflag=0; method=1; ifine=4; fine=1./real(ifine)
    lturbulence=1; lmesoscale_turb=.false.; lsettling=.false.; ldirect=1; ctl=0.
    if (log_interpol) error stop 'unexpected original configuration'
    call alloc_fixedfields
    call alloc_windfields
    call alloc_com
    call alloc_interpol
    call alloc_random(1)
    rannumb=0.
    ww=0.; rho=1.; drhodz=0.; tt=280.; tropopause=12000.
    allocate(part(1))
    memind(1)=1; memind(2)=2; memind(3)=1
  end subroutine prepare_grid

  ! A backward run has a negative LSYNCTIME (readoptions_mod.f90:1182) and positive local steps.
  subroutine run(end_time, first_step, next_step)
    integer, intent(in) :: end_time, first_step, next_step
    lsynctime=end_time*ldirect; mintime=next_step
    part(1)%xlon=place(position(1)); part(1)%ylat=place(position(2)); part(1)%z=real(position(3),dp)
    part(1)%turbvel%u=velocity(1); part(1)%turbvel%v=velocity(2); part(1)%turbvel%w=velocity(3)
    part(1)%mesovel%u=0.; part(1)%mesovel%v=0.; part(1)%mesovel%w=0.
    part(1)%icbt=1_2; part(1)%settling=0.; part(1)%idt=first_step
    part(1)%nstop=.false.; part(1)%alive=.true.; part(1)%tstart=0
    part(1)%npoint=1; part(1)%nclass=1
    call advance(0, 1, 0)
  end subroutine run

  ! A position that a binary32 cell fraction of the candidate can hold exactly.
  real(dp) function place(coordinate)
    real, intent(in) :: coordinate
    real :: fraction
    fraction=coordinate-real(int(coordinate))
    place=real(int(coordinate),dp)+real(fraction,dp)
  end function place

  subroutine write_row(kind, step)
    character(len=1), intent(in) :: kind
    integer, intent(in) :: step
    write(unit_out,'(a,2(1x,i0),3(1x,es23.16),5(1x,es16.9),1x,i0,1x,l1)') kind, row, step, part(1)%xlon, part(1)%ylat, &
      part(1)%z, wind_u, wind_v, part(1)%turbvel%u, part(1)%turbvel%v, part(1)%turbvel%w, part(1)%idt, part(1)%nstop
  end subroutine write_row

end program wind_frame_oracle
